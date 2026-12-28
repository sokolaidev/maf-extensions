"""Run profile-specific consumer checks against an immutable release image identity."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import bicep_avm_qualification
import bicep_qualification
import opentofu_random_qualification
import python_nonroot
import terraform_avm_qualification
import terraform_random_qualification
from build_hyperlight_aks_image import _smoke_output, verify_image
from container_release import ROOT, now, profiles, read, require_digest, write


def check(
    profile: str, image_id: str, directory: Path, *, published_runtime: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Run current probes; published_runtime must come from authenticated release qualification."""
    require_digest(image_id)
    if profile not in profiles():
        raise ValueError("Unknown image profile")
    published = None
    if published_runtime is not None:
        if (
            published_runtime.get("passed") is not True
            or published_runtime.get("profile") != profile
            or published_runtime.get("imageId") != image_id
            or published_runtime.get("containersRemaining") != []
        ):
            raise ValueError("Published runtime does not qualify the selected image")
        identity_key = {
            "bicep": "bicep",
            "bicep-avm": "bicepAvm",
            "terraform-avm": "terraformAvm",
            "opentofu-avm": "opentofuAvm",
            "terraform-random": "terraformRandom",
            "opentofu-random": "opentofuRandom",
        }.get(profile)
        if identity_key is not None:
            published = published_runtime[identity_key]
            if not isinstance(published, dict) or not published:
                raise ValueError("Published runtime lacks the image's build identity")
    crypto: dict[str, Any] = {}
    if profile in {"shell", "codeact-tools"} and published_runtime is None:
        crypto["powerShellCrypto"] = _check_powershell_crypto(profile, image_id)
    if profile == "antivirus":
        import antivirus_qualification

        result = asyncio.run(antivirus_qualification.check(image_id))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "antivirus": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile == "azure-diagrams":
        import check_azure_diagrams
        from consumer_qualification import validate_runtime

        with tempfile.TemporaryDirectory() as temporary:
            result = asyncio.run(check_azure_diagrams.check(image_id, Path(temporary) / profile))
        qualification = {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "azureDiagrams": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
        validate_runtime(qualification, {"imageId": image_id, "profile": profile})
        return qualification
    if profile == "azure-pricing":
        import check_live_azure_pricing

        result = asyncio.run(
            check_live_azure_pricing.check(image_id, directory=directory / "azure-pricing")
        )
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "live-public-api-sdk-consumer",
            "passed": True,
            "azurePricing": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile == "codeact-tools":
        import codeact_tools_qualification

        result = asyncio.run(codeact_tools_qualification.check_docker(image_id))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "codeactTools": result,
            **crypto,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile == "document-export":
        import document_export_qualification

        result = asyncio.run(
            document_export_qualification.check(image_id, directory=directory / "document-export")
        )
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "documentExport": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile == "document":
        import document_qualification

        result = asyncio.run(document_qualification.check(image_id))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "document": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile == "egress-proxy":
        import egress_proxy_qualification

        result = asyncio.run(egress_proxy_qualification.check(image_id))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "controlled-docker-consumer",
            "passed": True,
            "egressProxy": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile in {"drawio", "drawio-export"}:
        import drawio_export_qualification
        import drawio_qualification

        checker = drawio_qualification if profile == "drawio" else drawio_export_qualification
        result = asyncio.run(checker.check(image_id))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "drawio": result,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile == "hyperlight-aks-probe":
        from container_release import digest

        inputs = directory / "hyperlight-build-inputs.json"
        result = verify_image(image_id, digest(inputs).removeprefix("sha256:"))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "packaging",
            "passed": True,
            "result": result,
            "containersRemaining": [],
            "hypervisorExecutionVerified": False,
            "liveDeploymentVerified": False,
        }
    if profile == "bicep-docker-sbx":
        import bicep_docker_sbx_qualification

        result = asyncio.run(bicep_docker_sbx_qualification.check(image_id))
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "docker-sbx-consumer",
            "passed": True,
            "bicep": result,
            "sandboxesRemaining": result["sandboxesRemaining"],
            "liveDeploymentVerified": False,
        }
    if profile in {"bicep", "bicep-avm"}:
        command = (
            bicep_qualification.command()
            if profile == "bicep"
            else bicep_avm_qualification.command(published=published)
        )
    elif profile == "shell":
        command = [
            "/usr/local/bin/python3",
            "-c",
            (ROOT / "images/shell-sandbox/test_runner.py").read_text(encoding="utf-8"),
        ]
    elif profile == "python-nonroot":
        command = ["python3", "-I", "-c", python_nonroot.PROBE]
    elif profile == "graphviz":
        command = [
            "sh",
            "-ec",
            "printf 'digraph { a -> b }' | dot -Tpng -o /tmp/render.png; test -s /tmp/render.png",
        ]
    elif profile in {"terraform-avm", "opentofu-avm"}:
        command = terraform_avm_qualification.command(profile.split("-")[0], published=published)
    elif profile == "terraform-random":
        command = terraform_random_qualification.command()
    elif profile == "opentofu-random":
        command = opentofu_random_qualification.command()
    elif profile.startswith(("terraform-", "opentofu-")):
        command = [
            "/usr/local/bin/python3",
            "-c",
            (ROOT / "images/terraform-sandbox/test_runner.py").read_text(encoding="utf-8"),
        ]
    else:
        raise ValueError("No runtime qualification for this profile")
    output = _run_smoke(profile, image_id, command)
    result = None
    evidence_key = "bicepAvm" if profile == "bicep-avm" else "terraformAvm"
    if profile == "python-nonroot":
        evidence_key = "pythonNonroot"
        result = python_nonroot.evidence(output)
    elif profile == "bicep":
        evidence_key = "bicep"
        result = bicep_qualification.evidence(output, published=published)
    elif profile == "bicep-avm":
        result = bicep_avm_qualification.evidence(output, published=published)
    elif profile in {"terraform-avm", "opentofu-avm"}:
        evidence_key = "terraformAvm" if profile == "terraform-avm" else "opentofuAvm"
        result = terraform_avm_qualification.evidence(
            output, profile.split("-")[0], published=published
        )
    elif profile == "terraform-random":
        evidence_key = "terraformRandom"
        result = terraform_random_qualification.evidence(output, published=published)
    elif profile == "opentofu-random":
        evidence_key = "opentofuRandom"
        result = opentofu_random_qualification.evidence(output, published=published)
    if profile == "shell":
        import shell_qualification

        result = asyncio.run(shell_qualification.check(image_id))
        result["analyzerFixturesPassed"] = True
        return {
            "imageId": image_id,
            "profile": profile,
            "checkedAt": now(),
            "kind": "offline-sdk-consumer",
            "passed": True,
            "shell": result,
            **crypto,
            "containersRemaining": result["containersRemaining"],
            "liveDeploymentVerified": False,
        }
    return {
        "imageId": image_id,
        "profile": profile,
        "checkedAt": now(),
        **({evidence_key: result} if result is not None else {}),
        "containersRemaining": [],
        "kind": "offline-packaging",
        "passed": True,
        "liveDeploymentVerified": False,
    }


def _check_powershell_crypto(profile: str, image_id: str) -> dict[str, Any]:
    context = ROOT / "images/shell-sandbox"
    probe = (context / "test_crypto.ps1").read_text(encoding="utf-8")
    command = [
        "/opt/powershell/pwsh",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        probe,
    ]
    evidence = json.loads(_run_smoke(profile, image_id, command, verify_openssl=True))
    libraries = sorted(evidence["libraries"])
    if (
        evidence["powerShell"] != read(context / "image.json")["powershell"]["version"]
        or evidence["signatureVerified"] is not True
        or evidence["tls"] not in {"Tls12", "Tls13"}
        or not evidence["pythonSSL"].startswith("OpenSSL 4.")
        or len(libraries) != 2
        or not re.fullmatch(r"libcrypto\.so\.4(?:\.\d+)*", libraries[0])
        or not re.fullmatch(r"libssl\.so\.4(?:\.\d+)*", libraries[1])
    ):
        raise ValueError(f"{profile} failed OpenSSL 4 qualification")
    evidence["filesystemVerified"] = True
    print(f"{profile} {image_id} PowerShell crypto: {json.dumps(evidence)}")
    return evidence


def _verify_openssl_filesystem(name: str) -> None:
    # Export before starting the probe so private directories are covered without extra capabilities.
    required = {"libcrypto", "libssl"}
    with tempfile.TemporaryFile() as rootfs:
        subprocess.run(["docker", "export", name], stdout=rootfs, check=True, timeout=120)
        rootfs.seek(0)
        with tarfile.open(fileobj=rootfs, mode="r|") as archive:
            for entry in archive:
                for path in (entry.name, entry.linkname):
                    match = re.search(r"(?:^|/)(libcrypto|libssl)\.so\.([34])(?:\.|$)", path)
                    if not match:
                        continue
                    if match[2] == "3":
                        raise ValueError(f"OpenSSL 3 library in container filesystem: {path!r}")
                    if entry.isfile() or entry.islnk():
                        required.discard(match[1])
    if required:
        raise ValueError(f"Missing OpenSSL 4 libraries in container filesystem: {sorted(required)}")


def _run_smoke(
    profile: str, image_id: str, command: list[str], *, verify_openssl: bool = False
) -> bytes:
    name = "maf-release-check-" + uuid4().hex
    create = [
        "docker",
        "create",
        "--name",
        name,
        "--log-driver",
        "none",
        "--pull=never",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "256",
        "--memory",
        "1g",
        "--cpus",
        "2",
        "--tmpfs",
        "/tmp:rw,exec,size=512m",  # nosec B108 # Private container tmpfs.
        "--workdir",
        "/tmp",  # nosec B108 # Workdir in the private container tmpfs.
        "--entrypoint",
        command[0],
        image_id,
        *command[1:],
    ]
    if verify_openssl:
        create[2:2] = ["--env", "HOME=/tmp"]
    if profile in {"bicep", "bicep-avm"}:
        create[2:2] = ["--env", "DOTNET_BUNDLE_EXTRACT_BASE_DIR=/tmp/dotnet-bundle"]
    if profile == "bicep":
        create[2:2] = ["--tmpfs", f"{bicep_qualification.WORK}:rw,noexec,size=16m"]
    subprocess.run(create, check=True, capture_output=True, timeout=30)
    try:
        if verify_openssl:
            _verify_openssl_filesystem(name)
        start = ["docker", "start", "--attach", name]
        output = asyncio.run(
            _smoke_output(start, timeout=360)
            if profile in {"terraform-avm", "opentofu-avm", "opentofu-random", "terraform-random"}
            else _smoke_output(start)
        )
    finally:
        subprocess.run(
            ["docker", "rm", "--force", name], check=True, capture_output=True, timeout=30
        )
    remaining = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", f"name=^/{name}$"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    if remaining:
        raise ValueError(f"{profile} qualification left its container behind")
    return output


def main() -> None:
    """Record qualification of the selected image, never a mutable tag."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    candidate = read(args.candidate)
    result = check(candidate["profile"], candidate["imageId"], args.directory)
    write(args.directory / "runtime.json", result)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
