"""Dependency updates must reach every recipe and retain their exact source identities."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from container_image_inputs import (  # noqa: E402
    build_inputs,
    dockerfiles,
    inventory,
    stage_image,
    validate_version_line,
)
from select_image_security import affected  # noqa: E402

pytestmark = pytest.mark.workflow
DIGEST = "a" * 64


def test_every_dockerfile_is_pinned_and_has_a_scheduled_updater():
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    directories = [
        path
        for update in updates
        if update["package-ecosystem"] == "docker"
        for pattern in update.get("directories", [update.get("directory", "")])
        for path in ROOT.glob(pattern.lstrip("/"))
    ]
    for path in dockerfiles(ROOT):
        assert directories.count(path.parent) == 1, path
        for reference in inventory(path):
            validate_version_line(reference, path)


def test_only_locked_provider_compiler_is_excluded_from_image_updates():
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    excluded = set()
    for update in updates:
        if update["package-ecosystem"] != "docker":
            continue
        for pattern in update.get("directories", [update.get("directory", "")]):
            for directory in ROOT.glob(pattern.lstrip("/")):
                for exclusion in update.get("exclude-paths", []):
                    excluded.update(
                        path
                        for path in ROOT.glob(exclusion)
                        if path.parent == directory and inventory(path)
                    )
    assert excluded == {ROOT / "images/terraform-sandbox/prepared.Dockerfile"}
    compiler = stage_image(next(iter(excluded)), "provider-toolchain")
    expected = "go" + compiler.split(":")[1].split("-")[0]
    for manifest in (ROOT / "images/terraform-sandbox").glob("dependencies.*.json"):
        for provider in json.loads(manifest.read_text()).get("providers", []):
            if "source_build" in provider:
                assert provider["source_build"]["go_version"] == expected, manifest


def test_shared_wolfi_references_have_one_reviewed_digest():
    pins = {
        reference
        for path in dockerfiles(ROOT)
        for reference in inventory(path)
        if reference.startswith("cgr.dev/chainguard/wolfi-base:")
    }
    assert len(pins) == 1
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    group = next(
        update["groups"]["wolfi-runtime"]
        for update in updates
        if "wolfi-runtime" in update.get("groups", {})
    )
    assert group["patterns"] == ["chainguard/wolfi-base"]


def test_image_dependencies_only_open_security_updates_except_antivirus_python():
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    for update in updates:
        if update["package-ecosystem"] in {"uv", "github-actions"}:
            assert update.get("open-pull-requests-limit", 5) > 0
            continue
        if update.get("directory") == "/images/antivirus-sandbox":
            assert update["package-ecosystem"] == "docker"
            assert update["open-pull-requests-limit"] == 1
            assert update["allow"] == [{"dependency-name": "python"}]
            assert update["schedule"] == {
                "interval": "cron",
                "cronjob": "0 4 * * *",
                "timezone": "Etc/UTC",
            }
            assert update["cooldown"] == {"default-days": 0}
        else:
            assert update["open-pull-requests-limit"] == 0
        assert "target-branch" not in update
        groups = update["groups"].values()
        assert any(
            group.get("applies-to") == "security-updates" and group["patterns"] == ["*"]
            for group in groups
        )


def test_proxy_security_updates_cover_both_mirrors():
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    modules = [update for update in updates if update["package-ecosystem"] == "gomod"]
    assert len(modules) == 1
    update = modules[0]
    assert set(update["directories"]) == {
        f"/packages/maf-sandbox-{backend}/src/maf_sandbox_{backend}/_proxy/dependencies"
        for backend in ("docker", "wslc")
    }
    assert update["schedule"] == {
        "interval": "cron",
        "cronjob": "0 4 * * *",
        "timezone": "Etc/UTC",
    }
    assert update["cooldown"] == {"default-days": 0}
    assert update["ignore"] == [
        {"dependency-name": "*", "update-types": ["version-update:semver-major"]}
    ]
    assert "allow" not in update
    assert "exclude-paths" not in update
    assert "target-branch" not in update
    assert update["groups"] == {
        "proxy-modules": {"patterns": ["*"]},
        "proxy-modules-security": {"applies-to": "security-updates", "patterns": ["*"]},
    }
    assert update["commit-message"]["prefix"] == "fix"


def test_native_minor_updates_do_not_widen_image_compatibility_lines():
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]
    restricted = [
        update
        for update in updates
        if update["package-ecosystem"] in {"docker", "nuget"}
        or update.get("directory") == "/images/drawio-export"
    ]
    assert len(restricted) == 5
    for update in restricted:
        if update.get("directory") != "/images/antivirus-sandbox":
            assert update["schedule"]["interval"] == "weekly"
        assert update["ignore"] == [
            {
                "dependency-name": "*",
                "update-types": ["version-update:semver-major", "version-update:semver-minor"],
            }
        ]


@pytest.mark.parametrize(
    "recipe",
    [
        "azure-diagrams-sandbox/Dockerfile",
        "bicep-sandbox/Dockerfile",
        "bicep-sandbox/source.Dockerfile",
        "drawio-sandbox/Dockerfile",
        "drawio-export/Dockerfile",
        "python-nonroot/Dockerfile",
        "graphviz-sandbox/Dockerfile",
        "document-sandbox/Dockerfile",
        "document-export/Dockerfile",
        "shell-sandbox/Dockerfile",
        "terraform-sandbox/Dockerfile",
    ],
)
def test_acas_runtime_layers_exclude_build_time_devices(recipe):
    source = (ROOT / "images" / recipe).read_text()
    final = source.rsplit("FROM scratch", 1)
    assert len(final) == 2
    assert "COPY --from=flattened /rootfs/ /" in final[1]
    assert "--mount=type=bind,from=assembled,target=/source" in final[0]
    assert "tar -C /source --exclude='./dev/*'" in final[0]
    assert "COPY --from=assembled --exclude=" not in source
    assert "ENV PATH=" in final[1]
    assert "SSL_CERT_FILE=" in final[1]


def test_nonroot_python_fixture_pins_the_guest_and_compatibility_line():
    path = ROOT / "images/python-nonroot/Dockerfile"
    assert "USER 10001:10001" in path.read_text().split("FROM scratch")[1]
    for tag in ("3.13.12-slim-trixie", "3.15.0-slim-trixie", "3.14.11-slim-bookworm"):
        with pytest.raises(ValueError, match="compatibility line"):
            validate_version_line(f"python:{tag}@sha256:{DIGEST}", path)


def test_diagram_runtime_is_nonroot_on_both_backends():
    source = (ROOT / "images/azure-diagrams-sandbox/Dockerfile").read_text()
    runtime = source.split("FROM scratch", 1)[1]
    assert [line for line in runtime.splitlines() if line.startswith(("FROM ", "USER "))] == [
        "USER 10001:10001",
    ]


def test_document_export_omits_the_base_image_supervisor():
    recipe = (ROOT / "images/document-export/Dockerfile").read_text()
    flatten = next(line for line in recipe.splitlines() if "tar -C /source " in line)
    assert "--exclude='./usr/bin/pebble'" in flatten


@pytest.mark.parametrize("name", ["source.Dockerfile", "prepared.Dockerfile"])
def test_non_default_recipes_are_retained_as_build_inputs(name):
    assert ROOT / "images/bicep-sandbox" / name in build_inputs(ROOT)
    assert affected("images/bicep-sandbox/" + name) == ("bicep", "bicep-avm", "bicep-docker-sbx")


@pytest.mark.parametrize(
    "path",
    [
        "images/bicep-sandbox/dependencies.csproj",
        "images/drawio-export/requirements.txt",
        "packages/maf-sandbox-docker/src/maf_sandbox_docker/_proxy/dependencies/go.mod",
        "packages/maf-sandbox-wslc/src/maf_sandbox_wslc/_proxy/dependencies/go.sum",
        "packages/maf-sandbox-docker/src/maf_sandbox_docker/_proxy/dependencies/imports.go",
    ],
)
def test_native_manifests_are_hashed_and_select_consumers(path):
    assert ROOT / path in build_inputs(ROOT)
    assert affected(path)


@pytest.mark.parametrize(
    "new_tag,new_digest", [("1.27.3-alpine", DIGEST), ("1.27.2-alpine", "b" * 64)]
)
def test_tag_and_same_tag_digest_updates_change_evidence_and_select_all_engines(
    tmp_path, new_tag, new_digest
):
    context = tmp_path / "images/terraform-sandbox"
    context.mkdir(parents=True)
    recipe = context / "prepared.Dockerfile"
    recipe.write_text(
        f"FROM golang:1.27.2-alpine@sha256:{DIGEST} AS provider-toolchain\nFROM provider-toolchain AS build\n"
    )
    before = hashlib.sha256(recipe.read_bytes()).digest()
    recipe.write_text(
        f"FROM golang:{new_tag}@sha256:{new_digest} AS provider-toolchain\nFROM provider-toolchain AS build\n"
    )
    assert hashlib.sha256(recipe.read_bytes()).digest() != before
    assert inventory(recipe) == [f"golang:{new_tag}@sha256:{new_digest}"]
    assert recipe in build_inputs(tmp_path)
    assert set(affected("images/terraform-sandbox/prepared.Dockerfile")) == {
        "terraform-random",
        "opentofu-random",
        "terraform-avm",
        "opentofu-avm",
    }


@pytest.mark.parametrize(
    "reference", ["alpine:3.24", "python:latest", "${UNKNOWN}", "ubuntu@sha256:" + DIGEST]
)
def test_unpinned_or_hidden_external_inputs_are_refused(tmp_path, reference):
    recipe = tmp_path / "Dockerfile"
    recipe.write_text(f"FROM {reference}\n")
    with pytest.raises(ValueError):
        inventory(recipe)


def test_stages_supplied_parents_and_python_heredocs_are_not_external_images(tmp_path):
    recipe = tmp_path / "Dockerfile"
    recipe.write_text(
        f"ARG BASE_IMAGE=scratch\nFROM alpine:3.24@sha256:{DIGEST} AS build\n"
        "RUN python - <<'PY'\nfrom pathlib import Path\nPY\n"
        "FROM build AS second\nFROM ${BASE_IMAGE}\n"
    )
    assert inventory(recipe) == [f"alpine:3.24@sha256:{DIGEST}"]


@pytest.mark.parametrize(
    "default,stage", [("alpine:latest", "avm-archives"), ("empty-archives", "other")]
)
def test_module_archive_selector_requires_both_local_stages(tmp_path, default, stage):
    recipe = tmp_path / "Dockerfile"
    recipe.write_text(
        f"ARG MODULE_ARCHIVES={default}\nFROM scratch AS empty-archives\n"
        f"FROM scratch AS {stage}\nFROM ${{MODULE_ARCHIVES}} AS module-archives\n"
    )
    with pytest.raises(ValueError, match="module archive stages"):
        inventory(recipe)


@pytest.mark.parametrize(
    "reference",
    [
        "python:3.14-slim-trixie",
        "python:3.13-slim-bookworm",
        "golang:1.28.0-alpine",
        "mcr.microsoft.com/dotnet/sdk:11.0.100",
        "docker.io/sbx/shell:1.2.0",
        "docker.io/sbx/shell:latest",
    ],
)
def test_compatibility_family_changes_require_policy_review(reference):
    with pytest.raises(ValueError, match="compatibility"):
        validate_version_line(reference + "@sha256:" + DIGEST, Path("images/Dockerfile"))


def test_sdk_stage_must_be_literal_and_immutable(tmp_path):
    path = tmp_path / "source.Dockerfile"
    path.write_text("ARG SDK_IMAGE=scratch\nFROM ${SDK_IMAGE} AS build\n")
    with pytest.raises(ValueError, match="pinned literal"):
        stage_image(path, "build")


def test_external_copy_sources_require_a_tagged_digest(tmp_path):
    path = tmp_path / "Dockerfile"
    path.write_text("FROM scratch\nCOPY --from=alpine:latest /etc /etc\n")
    with pytest.raises(ValueError, match="COPY source"):
        inventory(path)
    path.write_text(f"FROM scratch\nCOPY --from=alpine:3.24@sha256:{DIGEST} /etc /etc\n")
    assert inventory(path) == [f"alpine:3.24@sha256:{DIGEST}"]


def test_json_manifests_cannot_own_image_pins():
    for name, keys in [
        ("shell-sandbox/image.json", {"baseImage"}),
        ("terraform-sandbox/image.json", {"base_image"}),
        ("bicep-sandbox/source.json", {"sdkImage", "sdkVersion", "packages"}),
    ]:
        assert not keys & json.loads((ROOT / "images" / name).read_text()).keys()


def test_proxy_build_consumes_native_manifests_without_mutating_them():
    for package in ("docker", "wslc"):
        context = ROOT / f"packages/maf-sandbox-{package}/src/maf_sandbox_{package}/_proxy"
        recipe = (context / "Dockerfile").read_text()
        assert "COPY dependencies/go.mod dependencies/go.sum /src/" in recipe
        assert "go get " not in recipe
        assert "GOFLAGS=-mod=readonly" in recipe


def test_proxy_import_anchors_include_external_test_dependencies(tmp_path):
    go = shutil.which("go")
    if go is None:
        pytest.skip("Go is needed to exercise its source parser")
    (tmp_path / "proxy.go").write_text(
        'package proxy\nimport ("net/http"; alias "example.com/client"; '
        '"github.com/ironsh/iron-proxy/internal/hostmatch")\n'
        '// import "example.com/not-an-import"\n'
    )
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "proxy_test.go").write_text('package proxy\nimport "example.com/test-only"\n')
    executable = tmp_path / ("proxy-imports.exe" if os.name == "nt" else "proxy-imports")
    environment = {**os.environ, "GOTOOLCHAIN": "local", "GOPROXY": "off", "GOSUMDB": "off"}
    # Cold-cache compilation has a separate budget from the parser's execution.
    subprocess.run(
        [go, "build", "-o", str(executable), str(ROOT / "scripts/proxy_dependency_imports.go")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=180,
        env=environment,
    )
    result = subprocess.run(
        [str(executable), str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
        env=environment,
    )
    assert '"example.com/client"' in result.stdout
    assert '"example.com/test-only"' in result.stdout
    assert "hostmatch" not in result.stdout
    assert "net/http" not in result.stdout
    assert "not-an-import" not in result.stdout
