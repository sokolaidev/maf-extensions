"""Retain and assess a labelled image without publishing or signing it."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import image_sqlite
from build_bicep_image import PROFILES as BICEP_PROFILES
from build_bicep_image import ROUTES, validate_route
from check_container_release_image import check
from container_release import (
    PREFIX,
    REPOSITORY,
    ROOT,
    digest,
    now,
    profiles,
    read,
    release_scan_passes,
    scan_result,
    validate_identity,
    version,
    write,
)
from container_release_oci import blob, validate_layout
from container_release_preflight import preflight
from image_layer_archive import ACAS_PROFILES, check_layer_archive
from image_security_evidence import (
    APPLICATION_INVENTORIES,
    record,
    verify_inventory,
    verify_profile_inventory,
)
from sqlite_vulnerability import not_affected


def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Run a bounded local build tool with errors propagated to the publication gate."""
    return subprocess.run(
        command,
        check=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        timeout=kwargs.pop("timeout", 2400),
        **kwargs,
    )


def labels(profile: str, release_version: str, revision: str) -> dict[str, str]:
    """Separate suite release labels from the upstream engine's own version labels."""
    return {
        "org.opencontainers.image.source": f"https://github.com/{REPOSITORY}",
        "org.opencontainers.image.revision": revision,
        "dev.sokolai.maf.image.profile": profile,
        "dev.sokolai.maf.image.version": release_version,
    }


def require_source(revision: str) -> None:
    """Require the dispatch, checked-out source and signed source to be identical."""
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("GITHUB_SHA") != revision
    ):
        raise ValueError("Release preparation requires the protected-main dispatch identity")
    if run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True).stdout.strip() != revision:
        raise ValueError("Workflow source and payload checkout differ")
    if run(
        ["git", "status", "--porcelain", "--untracked-files=normal"], cwd=ROOT, capture_output=True
    ).stdout:
        raise ValueError("Release preparation requires a clean checkout")


def assessment_failure(
    report: dict[str, Any], image_id: str, at: str, *, sbom: dict[str, Any] | None = None
) -> str:
    """Describe blocking packages without emitting untrusted workflow commands."""
    findings = [
        match
        for match in report["matches"]
        if match["vulnerability"]["severity"] == "Critical"
        and not_affected(match, sbom, image_id, at) is None
    ]
    lines = ["Critical assessment failed, including unfixed findings:"]
    for match in findings[:20]:
        vulnerability = match["vulnerability"]
        artifact = match.get("artifact") or {}
        fix = vulnerability.get("fix") or {}
        lines.append(
            "  Finding: "
            + json.dumps(
                {
                    "severity": vulnerability["severity"],
                    "id": vulnerability["id"],
                    "package": artifact.get("name", "unknown"),
                    "installed": artifact.get("version", "unknown"),
                    "type": artifact.get("type", "unknown"),
                    "fixState": fix.get("state", "unknown"),
                    "fixedVersions": fix.get("versions") or [],
                },
                ensure_ascii=True,
            )
        )
    if len(findings) > 20:
        lines.append(f"  {len(findings) - 20} additional blocking findings omitted.")
    lines.append("See retained grype.json and assessment.json for the full report.")
    return "\n".join(lines)


def assess(directory: Path, image_id: str, *, require_clean: bool = True) -> dict[str, Any]:
    """Retain High/Critical monitoring evidence and enforce the Critical publication threshold."""
    directory.mkdir(parents=True, exist_ok=True)
    run(
        [
            "syft",
            "scan",
            f"docker:{image_id}",
            "-o",
            f"syft-json={directory / 'sbom.syft.json'}",
            "-o",
            f"spdx-json={directory / 'sbom.spdx.json'}",
        ]
    )
    import chrome_inventory

    if chrome_inventory.retain(directory):
        run(
            [
                "syft",
                "convert",
                str(directory / "sbom.syft.json"),
                "-o",
                f"spdx-json={directory / 'sbom.spdx.json'}",
            ]
        )
    sbom = read(directory / "sbom.syft.json")
    verify_inventory(sbom, image_id)
    runtime = directory / "runtime.json"
    runtime_data = read(runtime) if runtime.exists() else {}
    profile = runtime_data.get("profile")
    # Monitoring older releases restores application metadata but has no candidate build.
    if (directory / "build.json").is_file():
        built = read(directory / "build.json")
        if (
            built["local_image_id"] != image_id
            or built["profile"] != profile
            or runtime_data.get("imageId") != image_id
        ):
            raise ValueError("Build and runtime identify different candidates")
        image_sqlite.verify_candidate(built["profile"], image_id, sbom)
    if profile in APPLICATION_INVENTORIES or (
        require_clean and profile in {"shell", "codeact-tools"}
    ):
        verify_profile_inventory(sbom, profile)
    if profile in BICEP_PROFILES:
        from bicep_source import verify_crypto_inventory
        from bicep_source import verify_inventory as verify_bicep_inventory

        if require_clean:
            verify_crypto_inventory(sbom)
        verify_bicep_inventory(read(directory / "sbom.syft.json"), runtime_data)
    if profile == "drawio-export":
        import drawio_export_qualification

        drawio_export_qualification.verify_inventory(
            read(directory / "sbom.syft.json"), runtime_data
        )
    write(directory / "grype.yaml", {})
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GRYPE_")}
    environment.update(
        GRYPE_DB_AUTO_UPDATE="true",
        GRYPE_DB_VALIDATE_AGE="true",
        GRYPE_DB_VALIDATE_BY_HASH_ON_START="true",
        GRYPE_DB_REQUIRE_UPDATE_CHECK="true",
        GRYPE_DB_MAX_ALLOWED_BUILT_AGE="48h",
        GRYPE_DB_MAX_UPDATE_CHECK_FREQUENCY="0",
    )
    run(["grype", "db", "update", "--config", str(directory / "grype.yaml")], env=environment)
    scan = subprocess.run(
        [
            "grype",
            f"sbom:{directory / 'sbom.syft.json'}",
            "--config",
            str(directory / "grype.yaml"),
            "--fail-on",
            "critical",
            "--output",
            "json",
            "--file",
            str(directory / "grype.json"),
        ],
        check=False,
        text=True,
        encoding="utf-8",
        timeout=1200,
        env=environment,
    )
    if scan.returncode not in (0, 2):
        raise ValueError("Vulnerability scanner did not complete")
    report = read(directory / "grype.json")
    result = scan_result(report, image_id, now(), sbom=sbom)
    write(directory / "assessment.json", result)
    raw = scan_result(report, image_id, result["assessedAt"])
    if (scan.returncode == 0) != release_scan_passes(raw):
        raise ValueError("Scanner exit status disagrees with the retained assessment")
    for decision in result.get("notAffected", []):
        print("Reviewed non-applicability: " + json.dumps(decision, ensure_ascii=True))
    if require_clean and not release_scan_passes(result):
        raise ValueError(assessment_failure(report, image_id, result["assessedAt"], sbom=sbom))
    if require_clean and result["outcome"] == "vulnerable":
        print(
            "::warning::High findings remain; publication permits them. See assessment.json and grype.json"
        )
    return result


def load_retained(layout: Path, image_id: str) -> None:
    """Load OCI bytes through Docker's CLI and require the same configuration identity."""
    with tempfile.TemporaryDirectory(prefix="maf-image-load-") as temporary:
        archive = Path(temporary) / "image.tar"
        # Skopeo's daemon transport can lag Docker's minimum API version.
        run(
            [
                "skopeo",
                "copy",
                "--format",
                "v2s2",
                f"oci:{layout}:candidate",
                f"docker-archive:{archive}:maf-release:retained",
            ]
        )
        run(["docker", "load", "--input", str(archive)])
    details = json.loads(
        run(["docker", "image", "inspect", "maf-release:retained"], capture_output=True).stdout
    )
    if len(details) != 1 or details[0]["Id"] != image_id:
        raise ValueError("Loaded image differs from retained candidate")


def retain(image_id: str, output: Path, *, acas: bool = False) -> dict[str, str]:
    """Convert once to OCI and reload its configuration for assessment."""
    layout = output / "oci"
    if layout.exists():
        raise ValueError("Candidate output already contains retained OCI bytes")
    with tempfile.TemporaryDirectory(prefix="maf-image-export-") as temporary:
        archive = Path(temporary) / "image.tar"
        run(["docker", "save", "--output", str(archive), image_id])
        if acas:
            write(
                output / "image-layers.json",
                {
                    "builtImageId": image_id,
                    "layersChecked": check_layer_archive(archive),
                    "specialFilesPresent": False,
                },
            )
        run(
            [
                "skopeo",
                "copy",
                "--format",
                "oci",
                f"docker-archive:{archive}",
                f"oci:{layout}:candidate",
            ]
        )
    descriptor = read(layout / "index.json")["manifests"][0]
    retained_id = read(blob(layout, descriptor))["config"]["digest"]
    identity = validate_layout(layout, retained_id)
    # OCI conversion rewrites configuration bytes; assess the reloaded retained image.
    load_retained(layout, retained_id)
    source = layout / "blobs" / "sha256" / identity["registryDigest"].removeprefix("sha256:")
    shutil.copyfile(source, output / "manifest.json")
    return identity


def prepare(
    profile: str,
    release_version: str,
    revision: str,
    attempt: str,
    output: Path,
    *,
    bicep_route: str = "upstream",
) -> dict[str, Any]:
    """Build and retain a candidate; no registry or signing credentials are required."""
    if profile not in profiles():
        raise ValueError("Unrecognized release profile")
    version(release_version)
    validate_route(bicep_route, profile)
    require_source(revision)
    preflight(profile, release_version, revision, attempt)
    if output.exists():
        raise ValueError("Use a fresh candidate directory")
    output.mkdir(parents=True)
    run(
        ["bash", "scripts/build_scan_image.sh", profile],
        cwd=ROOT,
        timeout=7200 if profile in {"terraform-avm", "opentofu-avm"} else 2400,
        env=os.environ | {"BICEP_ROUTE": bicep_route},
    )
    target = "maf-image-release:candidate"
    command = ["docker", "build", "--network", "none", "--platform", "linux/amd64", "--tag", target]
    for name, value in labels(profile, release_version, revision).items():
        command.extend(["--label", f"{name}={value}"])
    run([*command, "-"], input="FROM maf-image-scan:target\n")
    details = json.loads(run(["docker", "image", "inspect", target], capture_output=True).stdout)
    built_id = record(details, revision, profile)["local_image_id"]
    identity = retain(built_id, output, acas=profile in ACAS_PROFILES)
    details = json.loads(
        run(["docker", "image", "inspect", identity["imageId"]], capture_output=True).stdout
    )
    local = record(details, revision, profile)
    image_id = local["local_image_id"]
    if any(
        details[0]["Config"].get("Labels", {}).get(k) != v
        for k, v in labels(profile, release_version, revision).items()
    ):
        raise ValueError("Candidate release labels are missing or inconsistent")
    write(
        output / "build.json",
        local
        | {
            "version": release_version,
            "attemptId": attempt,
            "imageRepository": f"{PREFIX}/{profile}",
            "builtImageId": built_id,
        },
    )
    candidate = identity | {
        "profile": profile,
        "version": release_version,
        "sourceCommit": revision,
        "sourceRef": "refs/heads/main",
        "attemptId": attempt,
    }
    if profile in BICEP_PROFILES:
        candidate["bicepRoute"] = bicep_route
    validate_identity(candidate)
    write(output / "candidate.json", candidate)
    inputs = {"uv.lock": digest(ROOT / "uv.lock")}
    from container_image_inputs import build_inputs

    for path in build_inputs(ROOT):
        inputs[path.relative_to(ROOT).as_posix()] = digest(path)
    if profile == "azure-diagrams":
        from image_profile_inputs import reported_inputs

        for name in reported_inputs(profile, None):
            inputs[name] = digest(ROOT / name)
    write(output / "build-inputs.json", inputs)
    if profile == "hyperlight-aks-probe":
        for name in ("source.json", "build-inputs.json", "image-verification.json"):
            shutil.copyfile(
                Path(os.environ["RUNNER_TEMP"]) / "hyperlight-image" / name,
                output / f"hyperlight-{name}",
            )
        candidate["buildInputsSha256"] = digest(output / "hyperlight-build-inputs.json")
        write(output / "candidate.json", candidate)
    runtime = check(profile, image_id, output)
    if profile in BICEP_PROFILES:
        build = runtime["bicepAvm" if profile == "bicep-avm" else "bicep"]["build"]
        if build["route"] != bicep_route:
            raise ValueError("Built Bicep route differs from the dispatch selection")
    write(output / "runtime.json", runtime)
    assess(output, image_id)
    write(
        output / "preparation-index.json",
        {
            path.name: digest(path)
            for path in output.iterdir()
            if path.is_file() and path.name != "candidate.json"
        },
    )
    candidate["preparationEvidenceSha256"] = digest(output / "preparation-index.json")
    write(output / "candidate.json", candidate)
    return candidate


def main() -> None:
    """Prepare a candidate using the dispatch source, never an independently selected checkout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=profiles(), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bicep-route", choices=ROUTES, default="upstream")
    args = parser.parse_args()
    print(
        json.dumps(
            prepare(
                args.profile,
                args.version,
                os.environ["GITHUB_SHA"],
                os.environ["GITHUB_RUN_ID"],
                args.output,
                bicep_route=args.bicep_route,
            )
        )
    )


if __name__ == "__main__":
    main()
