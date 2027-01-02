"""Identify repository inputs attributable to an individual image in maintainer reports."""

from __future__ import annotations

import functools
import io
import subprocess
import tempfile
import zipfile
from pathlib import Path

import image_sqlite
from hyperlight_image_inputs import WHEELS, export_requirements
from image_scan_policy import BICEP_ROUTES
from image_security_evidence import PROVIDER_MANIFESTS

RUNTIME_RECIPES = {
    "azure-diagrams": "images/azure-diagrams-sandbox/Dockerfile",
    "azure-pricing": "images/azure-pricing-sandbox/Dockerfile",
    "bicep": "images/bicep-sandbox/source.Dockerfile",
    "bicep-avm": "images/bicep-sandbox/source.Dockerfile",
    "bicep-docker-sbx": "images/bicep-sandbox/source.Dockerfile",
    "python-nonroot": "images/python-nonroot/Dockerfile",
    "graphviz": "images/graphviz-sandbox/Dockerfile",
    "hyperlight-aks-probe": "images/hyperlight-sandbox/Dockerfile",
    "document": "images/document-sandbox/Dockerfile",
    "document-export": "images/document-export/Dockerfile",
    "drawio": "images/drawio-sandbox/Dockerfile",
    "drawio-export": "images/drawio-export/Dockerfile",
    "codeact-tools": "images/shell-sandbox/Dockerfile",
    "shell": "images/shell-sandbox/Dockerfile",
    "antivirus": "images/antivirus-sandbox/Dockerfile",
    **dict.fromkeys(
        ("terraform-random", "terraform-avm", "opentofu-random", "opentofu-avm"),
        "images/terraform-sandbox/Dockerfile",
    ),
}

# Files consumed from the primary build context by each target.
CONTEXT_FILES = {
    "antivirus": ("APKBUILD",),
    "azure-diagrams": ("Dockerfile.dockerignore", "requirements.txt", "DEJAVU-LICENSE"),
    "azure-pricing": ("image.json", "install.py"),
    "document": ("requirements.txt",),
    "document-export": (
        "requirements.txt",
        "mermaid.json",
        "install.py",
        "render.py",
        "DEJAVU-LICENSE",
        "NOTO-EMOJI-LICENSE",
    ),
    "drawio": ("DEJAVU-LICENSE",),
    "drawio-export": (
        "requirements.txt",
        "install.py",
        "export.py",
        "guard.js",
        "check-assets.py",
        "DEJAVU-LICENSE",
    ),
    "shell": (
        "image.json",
        "install.py",
        "ShellAudit.hs",
        "patch_shellcheck.py",
        "runner.py",
        "analyze.ps1",
        "analysis-output.ps1",
        "dependencies.json",
        "prepare_dependencies.py",
    ),
    "codeact-tools": ("image.json", "install.py", "codeact-tools.json"),
    "hyperlight-aks-probe": (".dockerignore",),
}


def reported_inputs(profile: str, bicep_route: str | None) -> set[str]:
    """List confirmed inputs for the built target, including inherited stages."""
    if profile == "egress-proxy":
        proxy = "packages/maf-sandbox-docker/src/maf_sandbox_docker/_proxy"
        files = (
            "Dockerfile",
            "dependencies/go.mod",
            "dependencies/go.sum",
            "iron.patch",
            "credential_gate.go",
            "credential_gate_test.go",
            "entrypoint.sh",
        )
        return {"LICENSE", "images/egress-proxy/Dockerfile", *(f"{proxy}/{name}" for name in files)}
    recipe = (
        "images/document-export/Dockerfile"
        if profile == "document-export"
        else RUNTIME_RECIPES[profile]
    )
    if profile in BICEP_ROUTES and bicep_route == "upstream":
        recipe = "images/bicep-sandbox/Dockerfile"
    context = recipe.rsplit("/", 1)[0]
    files = set(CONTEXT_FILES.get(profile, ()))
    paths = {recipe}
    if profile in image_sqlite.REDUCED:
        paths.update({"images/wolfi-runtime/APKBUILD", "images/wolfi-runtime/package.sh"})
    if profile in image_sqlite.UTILITIES:
        paths.update(
            f"images/wolfi-runtime/util-linux/{name}"
            for name in (*image_sqlite.NOTICES, "source.sh")
        )
    if profile == "azure-diagrams":
        module = "packages/maf-sandbox-diagram/src/maf_sandbox_diagram"
        paths.update(f"{module}/{name}" for name in ("_graph.py", "_runner.py", "UPSTREAM-LICENSE"))
    if profile in BICEP_ROUTES:
        files.update({"bicepconfig.json", "BICEP-LICENSE"})
        if bicep_route == "source":
            files.update({"source.json", "dependencies.csproj"})
            paths.update({"scripts/bicep_source.py", "scripts/container_image_inputs.py"})
    if profile == "bicep-avm":
        files.update(
            {
                "prepared.Dockerfile",
                "prepared.bicepconfig.json",
                "dependencies.bicep-avm.json",
                "dependencies.bicep-avm.policy.json",
            }
        )
        paths.add("scripts/bicep_dependencies.py")
    if profile == "bicep-docker-sbx":
        paths.update(
            {"images/bicep-docker-sbx/Dockerfile", "images/sbx-template/Dockerfile", "LICENSE"}
        )
    if profile in PROVIDER_MANIFESTS:
        engine = profile.split("-", 1)[0]
        files.update(
            {
                "prepared.Dockerfile",
                "image.json",
                "install.py",
                "runner.py",
                "build_go.py",
                f"build_{engine}.py",
                "build_providers.py",
                PROVIDER_MANIFESTS[profile],
            }
        )
        paths.update({"scripts/terraform_dependencies.py", "scripts/terraform_manifest.py"})
    if profile == "hyperlight-aks-probe":
        paths.add("uv.lock")
        for wheel in WHEELS:
            module = wheel.replace("-", "_")
            paths.update(
                f"packages/{wheel}/{name}"
                for name in ("pyproject.toml", "README.md", "LICENSE", f"src/{module}")
            )
        paths.update(
            {"samples/experimental/hyperlight-aks/probe.py", "scripts/hyperlight_image_smoke.py"}
        )
    return paths | {f"{context}/{name}" for name in files}


@functools.lru_cache(maxsize=32)
def locked_requirements(root: Path, revision: str) -> bytes | None:
    """Compare the image's exported requirements independently of other workspace members."""
    if not subprocess.check_output(["git", "ls-tree", revision, "--", "uv.lock"], cwd=root):
        return None
    archive = subprocess.check_output(
        [
            "git",
            "archive",
            "--format=zip",
            revision,
            "--",
            "uv.lock",
            "pyproject.toml",
            ":(glob)packages/*/pyproject.toml",
        ],
        cwd=root,
    )
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            files.extractall(workspace)
        destination = workspace / "requirements.txt"
        export_requirements(workspace, destination, frozen=True)
        return destination.read_bytes()
